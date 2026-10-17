"""Export selected stale reimbursements, including invoice numbers from uploads."""

from __future__ import annotations

import logging
import re
import tempfile
from dataclasses import dataclass, field
from datetime import datetime
from io import BytesIO
from pathlib import Path
from threading import Lock
from urllib.parse import quote
from uuid import uuid4

from openpyxl import Workbook
from openpyxl.styles import Font
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import ReimbursementAttachment, ReimbursementRecord
from app.invoice_parser import extract_digital_invoice_numbers, is_digital_invoice_number, parse_invoice
from app.services.stale_records import StaleRecordItem, get_stale_records

logger = logging.getLogger(__name__)

WARNING_EXPORT_COLUMNS = [
    "编号",
    "名称",
    "状态",
    "金额",
    "申请人",
    "报销给谁",
    "备注",
    "附件数",
    "最近状态变更",
    "停滞天数",
    "发票编号",
    "Notion链接",
]

_PDF_NAME_RE = re.compile(r"\.pdf(?:$|\?)", re.IGNORECASE)

_EXPORT_JOBS: dict[str, "ExportJob"] = {}
_EXPORT_LOCK = Lock()


@dataclass
class ExportJob:
    id: str
    title: str = "导出 Excel"
    status: str = "queued"
    total: int = 0
    processed: int = 0
    message: str = ""
    filename: str = ""
    content: bytes | None = None
    error: str = ""
    files: list[dict] = field(default_factory=list)


def _set_export_job(job_id: str, **updates) -> None:
    with _EXPORT_LOCK:
        job = _EXPORT_JOBS[job_id]
        for key, value in updates.items():
            setattr(job, key, value)


def get_export_job(job_id: str) -> dict:
    with _EXPORT_LOCK:
        job = _EXPORT_JOBS.get(job_id)
        if job is None:
            raise KeyError(job_id)
        return {
            "id": job.id,
            "title": job.title,
            "status": job.status,
            "total": job.total,
            "processed": job.processed,
            "skipped": 0,
            "message": job.message,
            "files": list(job.files),
            "error": job.error,
            "download_url": job.files[0]["download_url"] if job.files else "",
            "file_name": job.filename,
        }


def get_export_job_file(job_id: str) -> tuple[bytes, str]:
    with _EXPORT_LOCK:
        job = _EXPORT_JOBS.get(job_id)
        if job is None or job.status != "completed" or not job.content:
            raise KeyError(job_id)
        return job.content, job.filename


def create_export_job(total: int) -> dict:
    job = ExportJob(id=uuid4().hex, total=total, message=f"待导出 {total} 条。")
    with _EXPORT_LOCK:
        _EXPORT_JOBS[job.id] = job
    return get_export_job(job.id)


def unique_preserve(values: list[str]) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for value in values:
        text = value.strip()
        if not text or text in seen:
            continue
        seen.add(text)
        result.append(text)
    return result


def extract_invoice_numbers_from_name(name: str | None) -> list[str]:
    if not name:
        return []
    return unique_preserve(extract_digital_invoice_numbers(name))


def looks_like_pdf_name(name: str | None, url: str | None = None) -> bool:
    """True when the uploaded file is a PDF, based on filename or URL."""
    return bool(_PDF_NAME_RE.search(name or "") or _PDF_NAME_RE.search(url or ""))


def invoice_numbers_from_pdf(path: Path) -> list[str]:
    numbers: list[str] = []
    try:
        invoice = parse_invoice(path)
    except Exception as exc:
        logger.warning("Could not parse invoice PDF %s: %s", path, exc)
    else:
        if is_digital_invoice_number(invoice.invoice_no):
            numbers.append(invoice.invoice_no)
    numbers.extend(extract_invoice_numbers_from_name(path.name))
    return unique_preserve(numbers)


def collect_invoice_numbers(
    attachments: list[ReimbursementAttachment],
    pdf_paths: list[Path] | None = None,
) -> list[str]:
    numbers: list[str] = []
    for attachment in attachments:
        if not looks_like_pdf_name(attachment.file_name, attachment.notion_file_url):
            continue
        numbers.extend(extract_invoice_numbers_from_name(attachment.file_name))
        if attachment.local_path:
            local = Path(attachment.local_path)
            if local.is_file():
                numbers.extend(invoice_numbers_from_pdf(local))
    for path in pdf_paths or []:
        numbers.extend(invoice_numbers_from_pdf(path))
    return unique_preserve(numbers)


def attachments_for_record(
    session: Session,
    notion_page_id: str,
) -> list[ReimbursementAttachment]:
    return session.scalars(
        select(ReimbursementAttachment).where(
            ReimbursementAttachment.notion_page_id == notion_page_id
        )
    ).all()


def _filter_pdf_media(media_items: list[dict]) -> list[dict]:
    seen: set[tuple[str, str]] = set()
    filtered: list[dict] = []
    for item in media_items:
        name = str(item.get("name") or "")
        url = str(item.get("url") or "")
        if not looks_like_pdf_name(name, url):
            continue
        key = (name, url)
        if key in seen:
            continue
        seen.add(key)
        filtered.append(item)
    return filtered


def download_invoice_pdfs_for_record(
    session: Session,
    record: ReimbursementRecord,
    dest_dir: Path,
) -> list[Path]:
    from app.config import init_config, load_settings
    from app.downloader import download_media
    from app.notion_client import create_client
    from app.services.processing import _attachments_for_record

    init_config()
    settings = load_settings(mode_override="download")
    notion = create_client(settings.notion_token)
    media_items = _attachments_for_record(
        session,
        record.notion_page_id,
        settings,
        notion,
    )
    pdf_items = _filter_pdf_media(media_items)
    if not pdf_items:
        return []

    record_dir = dest_dir / record.notion_page_id
    record_dir.mkdir(parents=True, exist_ok=True)
    downloaded = download_media(pdf_items, str(record_dir))
    return [Path(item["path"]) for item in downloaded if item.get("type") == "pdf"]


def selected_stale_items(
    session: Session,
    notion_page_ids: list[str],
) -> list[StaleRecordItem]:
    wanted = {item.strip() for item in notion_page_ids if item and item.strip()}
    if not wanted:
        return []
    return [
        item
        for item in get_stale_records(session)
        if item.record.notion_page_id in wanted
    ]


def build_warning_export_bytes(
    items: list[StaleRecordItem],
    invoice_numbers: dict[str, list[str]],
) -> bytes:
    workbook = Workbook()
    worksheet = workbook.active
    if worksheet is None:
        raise RuntimeError("Failed to create worksheet")
    worksheet.title = "停滞预警"

    worksheet.append(WARNING_EXPORT_COLUMNS)
    header_font = Font(bold=True)
    for cell in worksheet[1]:
        cell.font = header_font

    for item in items:
        record = item.record
        numbers = invoice_numbers.get(record.notion_page_id, [])
        worksheet.append(
            [
                record.number or "",
                record.title or "",
                record.status or "",
                record.amount,
                record.applicant or "",
                record.reimbursed_to or "",
                record.remark or "",
                record.attachment_count,
                item.last_progress_date.isoformat(),
                item.stale_days,
                "、".join(numbers),
                record.notion_url or "",
            ]
        )

    for column in worksheet.columns:
        max_length = 0
        column_letter = column[0].column_letter
        for cell in column:
            if cell.value is not None:
                max_length = max(max_length, len(str(cell.value)))
        worksheet.column_dimensions[column_letter].width = min(max_length + 2, 60)

    buffer = BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


def export_filename(now: datetime | None = None) -> str:
    stamp = (now or datetime.now()).strftime("%Y-%m-%d_%H-%M-%S")
    return f"停滞预警导出_{stamp}.xlsx"


def content_disposition(filename: str) -> str:
    ascii_name = "stale-warnings.xlsx"
    return f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(filename)}"


def export_selected_warnings(
    session: Session,
    notion_page_ids: list[str],
    *,
    fetch_pdfs=None,
    on_progress=None,
) -> tuple[bytes, str] | None:
    items = selected_stale_items(session, notion_page_ids)
    if not items:
        return None

    resolve_pdfs = fetch_pdfs or download_invoice_pdfs_for_record
    invoice_numbers: dict[str, list[str]] = {}
    if on_progress:
        on_progress(processed=0, total=len(items), message="开始读取发票 PDF。")
    with tempfile.TemporaryDirectory(prefix="warning-export-") as tmp:
        dest_dir = Path(tmp)
        for index, item in enumerate(items, start=1):
            attachments = attachments_for_record(session, item.record.notion_page_id)
            pdf_paths: list[Path] = []
            try:
                pdf_paths = resolve_pdfs(session, item.record, dest_dir)
            except Exception as exc:
                logger.warning(
                    "Could not download invoice PDFs for %s: %s",
                    item.record.notion_page_id,
                    exc,
                )
            invoice_numbers[item.record.notion_page_id] = collect_invoice_numbers(
                attachments,
                pdf_paths,
            )
            if on_progress:
                label = item.record.title or item.record.number or item.record.notion_page_id
                on_progress(
                    processed=index,
                    total=len(items),
                    message=f"正在处理 {label}（{index}/{len(items)}）",
                )

    return build_warning_export_bytes(items, invoice_numbers), export_filename()


def run_export_job(job_id: str, notion_page_ids: list[str]) -> None:
    from app.db.database import SessionLocal

    session = SessionLocal()
    try:
        items = selected_stale_items(session, notion_page_ids)
        _set_export_job(
            job_id,
            status="running",
            total=len(items),
            processed=0,
            message=f"待导出 {len(items)} 条。",
        )
        if not items:
            _set_export_job(job_id, status="failed", error="empty", message="没有可导出的预警条目。")
            return

        def on_progress(*, processed, total, message=""):
            _set_export_job(
                job_id,
                processed=processed,
                total=total,
                message=message,
            )

        exported = export_selected_warnings(
            session,
            notion_page_ids,
            on_progress=on_progress,
        )
        if exported is None:
            _set_export_job(job_id, status="failed", error="empty", message="没有可导出的预警条目。")
            return

        content, filename = exported
        _set_export_job(
            job_id,
            status="completed",
            processed=len(items),
            total=len(items),
            filename=filename,
            content=content,
            files=[
                {
                    "file_name": filename,
                    "file_type": "xlsx",
                    "download_url": f"/warnings/export-jobs/{job_id}/file",
                }
            ],
            message="导出完成。",
        )
    except Exception as exc:
        logger.exception("Warning export job %s failed", job_id)
        _set_export_job(job_id, status="failed", error=str(exc), message="导出失败。")
    finally:
        session.close()
