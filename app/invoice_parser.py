"""Extract structured data from Chinese electronic VAT invoice PDFs.

This module parses the text layer of ``.pdf`` files produced by Chinese tax
authorities and returns header fields (invoice number, date, buyer, seller) as
well as line-item details (category, name, spec, unit, quantity, price, etc.).
"""

from __future__ import annotations

import os
import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path

import pdfplumber

# 全电发票号码为 20 位数字，前两位是开票年份（近年为 26）。
# 不要把统一社会信用代码（18 位）、银行账号、文件名里的 19 位流水号当成发票号。
DIGITAL_INVOICE_NO_RE = re.compile(r"(?<!\d)(2\d{19})(?!\d)")
LABELED_INVOICE_NO_RE = re.compile(r"发票号码\s*[:：]?\s*(2\d{19})")


def is_digital_invoice_number(value: str | None) -> bool:
    """True for a 20-digit fully-digital VAT invoice number (year prefix 20–29)."""
    if not value:
        return False
    return bool(re.fullmatch(r"2\d{19}", value.strip()))


def extract_digital_invoice_numbers(text: str) -> list[str]:
    """Return unique 全电发票号码 from text, preferring a labeled 发票号码."""
    if not text:
        return []
    seen: set[str] = set()
    result: list[str] = []
    labeled = LABELED_INVOICE_NO_RE.search(text)
    if labeled:
        number = labeled.group(1)
        seen.add(number)
        result.append(number)
    for number in DIGITAL_INVOICE_NO_RE.findall(text):
        if number in seen:
            continue
        seen.add(number)
        result.append(number)
    return result


def normalize_spaces(text: str) -> str:
    """Collapse consecutive whitespace into a single space and strip."""
    return re.sub(r"\s+", " ", text).strip()


def clean_name(name: str | None) -> str | None:
    """Remove all whitespace from a party name (buyer/seller)."""
    if not name:
        return name
    return re.sub(r"\s+", "", name).strip()


def clean_product_name(name: str) -> str:
    """Remove spaces between adjacent Chinese characters in product names."""
    return re.sub(r"(?<=[一-龥])\s+(?=[一-龥])", "", name)


@dataclass
class InvoiceItem:
    category: str
    name: str
    spec: str
    unit: str
    qty: float
    unit_price: float
    amount: float
    tax_rate: float
    tax: float
    # 折扣行 (negative 金额/税额 rows printed under the item) net out the line.
    discount_amount: float = 0.0
    discount_tax: float = 0.0

    @property
    def net_amount(self) -> float:
        return self.amount + self.discount_amount

    @property
    def net_tax(self) -> float:
        return self.tax + self.discount_tax

    @property
    def total(self) -> float:
        """Total amount including tax (价税合计) after 折扣行."""
        return self.net_amount + self.net_tax

    @property
    def tax_inclusive_unit_price(self) -> float:
        """Unit price that includes tax so unit_price * qty == total."""
        if not self.qty:
            return 0.0
        return self.total / self.qty


@dataclass
class Invoice:
    invoice_no: str | None
    date: str | None
    buyer: str | None
    seller: str | None
    items: list[InvoiceItem] = field(default_factory=list)
    source_path: Path | None = None
    # 价税合计 (小写) printed by the invoice, when the text layer exposes it.
    total_amount: float | None = None

    @property
    def items_total(self) -> float:
        return round(sum(item.total for item in self.items), 2)


def parse_invoice_text(text: str) -> Invoice:
    """Parse invoice text extracted from a PDF and return an ``Invoice`` object."""
    lines = [normalize_spaces(line) for line in text.split("\n") if normalize_spaces(line)]
    full_text = normalize_spaces(text)

    invoice_no = _extract_invoice_no(full_text)
    date = _extract_date(full_text)
    buyer, seller = _extract_parties(full_text)
    buyer = clean_name(buyer)
    seller = clean_name(seller)
    items = _extract_items(lines)

    return Invoice(
        invoice_no=invoice_no,
        date=date,
        buyer=buyer,
        seller=seller,
        items=items,
        total_amount=_extract_total_amount(full_text),
    )


def parse_invoice(pdf_path: str | os.PathLike) -> Invoice:
    """Parse a single invoice PDF and return an ``Invoice`` object.

    Multi-page invoices (common when several 折扣行 push the table onto a second
    page) must be read page by page, otherwise discounts on later pages are lost.
    """
    path = Path(pdf_path)
    with pdfplumber.open(str(path)) as pdf:
        text = "\n".join(page.extract_text() or "" for page in pdf.pages)
    invoice = parse_invoice_text(text)
    invoice.source_path = path
    return invoice


def _extract_invoice_no(text: str) -> str | None:
    numbers = extract_digital_invoice_numbers(text)
    return numbers[0] if numbers else None


def _extract_date(text: str) -> str | None:
    match = re.search(r"(\d{4})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日", text)
    if not match:
        return None
    return f"{match.group(1)}年{match.group(2).zfill(2)}月{match.group(3).zfill(2)}日"


# 价税合计（大写）…（小写）¥13.94 — the authoritative total printed by the invoice.
# Require a decimal part so a 20-digit 发票号码 can never be mistaken for the total.
_TOTAL_AMOUNT_RE = re.compile(
    r"[（(]\s*小写\s*[)）]\s*[¥￥]?\s*([\d,]+\.\d{2})(?!\d)"
)


def _extract_total_amount(text: str) -> float | None:
    match = _TOTAL_AMOUNT_RE.search(text)
    if not match:
        return None
    try:
        return float(match.group(1).replace(",", ""))
    except ValueError:
        return None


def _extract_parties(text: str) -> tuple[str | None, str | None]:
    """Extract buyer and seller names from the invoice header."""
    buyer: str | None = None
    seller: str | None = None

    # Common layout: 购 名称：X 销 名称：Y
    match = re.search(
        r"购\s*名称[：:]\s*([^销]+?)\s+销\s*名称[：:]\s*(.+?)(?=\s+[买售方信]|\s+统一社会信用代码|$)",
        text,
    )
    if match:
        buyer = match.group(1).strip()
        seller = match.group(2).strip()

    # Fallback for invoices where buyer/seller are laid out differently.
    if not buyer or not seller:
        if "南方科技大学" in text:
            buyer = "南方科技大学"
            match = re.search(
                r"南方科技大学(?:\s+124403005521093031)?\s+"
                r"([一-龥]+(?:公司|经营部|厂|店|部|中心|研究院|所))",
                text,
            )
            if match:
                seller = match.group(1).strip()

    return buyer, seller


_ITEM_LINE_RE = re.compile(r"%\s*-?\d+(?:\.\d+)?$")
_ITEM_STOP_RE = re.compile(
    r"^(合\s*计|小\s*计|价税合计|备\s*注|开票人|下载次数|订单|[¥￥])"
)
_ITEM_TABLE_HEADER_RE = re.compile(r"项目名\s*称?.*规格型号")


def _group_item_lines(item_lines: list[str]) -> list[list[str]]:
    grouped: list[list[str]] = []
    current: list[str] = []
    for line in item_lines:
        if line.startswith("*") or _ITEM_LINE_RE.search(line):
            if current:
                grouped.append(current)
            current = [line]
            continue
        if not current:
            continue
        if _ITEM_STOP_RE.search(line):
            grouped.append(current)
            current = []
            continue
        current.append(line)
    if current:
        grouped.append(current)
    return grouped


def _items_from_lines(item_lines: list[str], items: list[InvoiceItem] | None = None) -> list[InvoiceItem]:
    """Parse item rows, appending to ``items`` so page-spanning discounts still attach."""
    if items is None:
        items = []
    for group in _group_item_lines(item_lines):
        parsed = _parse_item_group(group)
        if parsed is not None:
            items.append(parsed)
            continue
        discount = _parse_discount_group(group)
        if discount is not None and items:
            amount, tax = discount
            items[-1].discount_amount += amount
            items[-1].discount_tax += tax
    return items


def _extract_items(lines: list[str]) -> list[InvoiceItem]:
    """Parse every item table in the text.

    Invoices can wrap onto a second page (each page repeats the 项目名称 header)
    and rows may also sit below an empty 合 计. Walk each table block in order so
    discounts found on a later page still attach to the item they belong to.
    """
    items: list[InvoiceItem] = []
    idx = 0
    total = len(lines)
    while idx < total:
        if not _ITEM_TABLE_HEADER_RE.search(lines[idx]):
            idx += 1
            continue
        idx += 1
        block: list[str] = []
        while idx < total:
            line = lines[idx]
            if _ITEM_TABLE_HEADER_RE.search(line):
                break
            if line.startswith("合 计") or line.startswith("价税合计"):
                idx += 1
                break
            block.append(line)
            idx += 1
        _items_from_lines(block, items)

    if items:
        return items

    # Stamp-style PDFs often emit an empty table, then the real rows after 合计.
    return _items_from_lines(lines)


def _split_glued_qty_price(glued: str, amount: float) -> tuple[float, float] | None:
    """Recover qty and unit price when PDF text glued them, e.g. ``1203.98`` for 1 × 203.98."""
    if not re.fullmatch(r"\d+\.\d+", glued):
        return None
    integer, frac = glued.split(".", 1)
    if len(integer) < 2:
        return None
    tolerance = max(0.05, abs(amount) * 0.002)
    for qty_len in range(1, len(integer)):
        qty_str = integer[:qty_len]
        price_int = integer[qty_len:]
        if qty_str.startswith("0") or not price_int:
            continue
        qty = float(qty_str)
        price = float(f"{price_int}.{frac}")
        if qty <= 0 or price <= 0:
            continue
        if abs(qty * price - amount) <= tolerance:
            return qty, price
    return None


def _looks_like_product_name(token: str) -> bool:
    """True when a would-be 单位 token is really the product name."""
    if not token:
        return False
    if "*" in token:
        return True
    return len(token) > 4


def _take_qty_price_amount(
    tokens: list[str],
) -> tuple[list[str], str, float, float, float] | None:
    """Split trailing unit/qty/price/amount tokens from a line-item prefix."""
    if len(tokens) < 3:
        return None
    try:
        amount = float(tokens[-1])
    except ValueError:
        return None

    if len(tokens) >= 4:
        try:
            unit_price = float(tokens[-2])
            qty = float(tokens[-3])
            unit = tokens[-4]
            # Rows without a 单位 column (e.g. 价外费用) put the product name here.
            if not tokens[:-4] and _looks_like_product_name(unit):
                return tokens[:-3], "", qty, unit_price, amount
            return tokens[:-4], unit, qty, unit_price, amount
        except ValueError:
            pass

    try:
        float(tokens[-2])
    except ValueError:
        return None
    split = _split_glued_qty_price(tokens[-2], amount)
    if split is None:
        return None
    qty, unit_price = split
    return tokens[:-3], tokens[-3], qty, unit_price, amount


def _parse_discount_group(lines: list[str]) -> tuple[float, float] | None:
    """Parse a 折扣行, e.g. ``*金属制品*手套 -0.88 13% -0.12``.

    Discount rows carry a negative 金额 and 税额 but no 数量/单价, so
    ``_parse_item_group`` rejects them. They must be netted into the preceding
    item or every sum of parsed items overshoots the invoice 价税合计.
    """
    first_line = lines[0]
    tax_match = re.search(r"(-?\d+(?:\.\d+)?%\s*-?\d+(?:\.\d+)?)\s*$", first_line)
    if not tax_match:
        return None

    tax_parts = re.split(r"\s+", tax_match.group(1).strip())
    if len(tax_parts) != 2:
        return None
    try:
        tax = float(tax_parts[1])
    except ValueError:
        return None
    if tax >= 0:
        return None

    tokens = first_line[: tax_match.start()].strip().split()
    if not tokens:
        return None
    if not re.fullmatch(r"-\d+(?:\.\d+)?", tokens[-1]):
        return None
    try:
        amount = float(tokens[-1])
    except ValueError:
        return None
    return amount, tax


def _parse_item_group(lines: list[str]) -> InvoiceItem | None:
    """Parse a single invoice line item, including multi-line product names."""
    first_line = lines[0]
    continuations = lines[1:]

    # Tax rate and tax amount always appear at the end of the first line.
    tax_match = re.search(r"(\d+(?:\.\d+)?%\s*-?\d+(?:\.\d+)?)\s*$", first_line)
    if not tax_match:
        return None

    tax_part = tax_match.group(1)
    prefix = first_line[: tax_match.start()].strip()

    tax_rate_str, tax_str = re.split(r"\s+", tax_part.strip())
    tax_rate = float(tax_rate_str.replace("%", ""))
    tax = float(tax_str)

    tokens = prefix.split()
    parsed = _take_qty_price_amount(tokens)
    if parsed is None:
        return None
    remaining, unit, qty, unit_price, amount = parsed

    spec = "无"
    if remaining:
        candidate = remaining[-1]
        is_category = candidate.startswith("*") and "*" in candidate[1:]
        looks_like_spec = (
            bool(re.search(r"[0-9a-zA-Z*×xX\-/_\.（）()米]", candidate))
            and len(candidate) <= 25
        )
        if looks_like_spec and not is_category:
            spec = candidate
            name_parts = remaining[:-1]
        else:
            name_parts = remaining
    else:
        name_parts = []

    # A real 包装单位 is a short Chinese word; anything with digits or letters is
    # a 规格型号 that the invoice printed without a unit column.
    if unit and re.search(r"[0-9A-Za-z]", unit):
        if spec == "无":
            spec = unit
        unit = ""

    name_parts.extend(continuations)
    name = " ".join(name_parts).strip()
    name = re.sub(r"\s+", " ", name)
    name = clean_product_name(name)

    category = ""
    match = re.match(r"\*([^*]+)\*(.*)", name)
    if match:
        category = match.group(1)
        name = f"*{category}*{match.group(2).strip()}"

    return InvoiceItem(
        category=category,
        name=name,
        spec=spec,
        unit=unit,
        qty=qty,
        unit_price=unit_price,
        amount=amount,
        tax_rate=tax_rate,
        tax=tax,
    )


_EXCLUDED_INVOICE_NAME_RE = re.compile(r"送货单|入库清单|耗材入库")
_QTY_PRICE_ABS_TOLERANCE = 0.05
_QTY_PRICE_REL_TOLERANCE = 0.002
_TAX_TOLERANCE = 0.05


@dataclass(frozen=True)
class InvoiceParseIssue:
    file_name: str
    reason: str
    path: Path | None = None


def is_excluded_invoice_filename(name: str | None) -> bool:
    """True for generated 送货单 / 入库清单 PDFs that should not be parsed as invoices."""
    if not name:
        return False
    return bool(_EXCLUDED_INVOICE_NAME_RE.search(Path(name).name))


def list_pdf_paths(pdf_dir: str | os.PathLike) -> list[Path]:
    """Return sorted PDF paths in ``pdf_dir``, ignoring Finder metadata files."""
    directory = Path(pdf_dir)
    if not directory.exists():
        return []
    return sorted(path for path in directory.glob("*.pdf") if path.name != ".DS_Store")


def invoice_check_messages(invoice: Invoice) -> list[str]:
    """Return human-readable mismatches for 发票号 and 数量×单价 / 税额."""
    messages: list[str] = []
    if not is_digital_invoice_number(invoice.invoice_no):
        shown = invoice.invoice_no or "空"
        messages.append(f"发票号不是20位全电号码（{shown}）")
    for item in invoice.items:
        computed = item.qty * item.unit_price
        tolerance = max(_QTY_PRICE_ABS_TOLERANCE, abs(item.amount) * _QTY_PRICE_REL_TOLERANCE)
        if abs(computed - item.amount) > tolerance:
            messages.append(
                f"{item.name}：数量×单价={computed:.2f}，金额={item.amount:.2f}"
            )
        if item.tax_rate:
            expected_tax = round(item.amount * item.tax_rate / 100.0, 2)
            if abs(expected_tax - round(item.tax, 2)) > _TAX_TOLERANCE:
                messages.append(
                    f"{item.name}：按税率{item.tax_rate:g}%税额应为 {expected_tax:.2f}，票面 {item.tax:.2f}"
                )
    return messages


def parse_invoice_files(pdf_paths: Iterable[str | os.PathLike]) -> tuple[list[Invoice], list[InvoiceParseIssue]]:
    """Parse the given PDFs, skipping 送货单 and files that cannot yield line items."""
    invoices: list[Invoice] = []
    issues: list[InvoiceParseIssue] = []
    seen: set[str] = set()
    for raw_path in pdf_paths:
        pdf_path = Path(raw_path)
        key = str(pdf_path.resolve()) if pdf_path.exists() else str(pdf_path)
        if key in seen:
            continue
        seen.add(key)
        if is_excluded_invoice_filename(pdf_path.name):
            issues.append(InvoiceParseIssue(pdf_path.name, "非发票 PDF", pdf_path))
            continue
        if not pdf_path.exists():
            issues.append(InvoiceParseIssue(pdf_path.name, "文件不存在", pdf_path))
            continue
        try:
            invoice = parse_invoice(pdf_path)
        except Exception as exc:
            issues.append(InvoiceParseIssue(pdf_path.name, f"解析失败：{exc}", pdf_path))
            continue
        if not invoice.items:
            reason = (
                f"未识别到明细（发票号 {invoice.invoice_no}）"
                if invoice.invoice_no
                else "未识别到发票明细"
            )
            issues.append(InvoiceParseIssue(pdf_path.name, reason, pdf_path))
            continue
        invoices.append(invoice)
    return invoices, issues


def parse_all_invoices(pdf_dir: str | os.PathLike) -> list[Invoice]:
    """Parse invoice PDFs in ``pdf_dir``, skipping unreadable or non-invoice files."""
    invoices, _issues = parse_invoice_files(list_pdf_paths(pdf_dir))
    return invoices
