"""Shared processing hooks for CLI and backend actions."""

from dataclasses import dataclass, field
from datetime import datetime
import logging
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.cleanup import cleanup_artifacts, clear_all_data
from app.config import init_config, load_settings
from app.db.models import ReimbursementAttachment, ReimbursementRecord
from app.downloader import download_media, resolve_download_path
from app.notion_client import (
    create_client,
    extract_property_value,
    get_database_property_type,
    update_page_text_property,
)
from app.pdf_service import build_pdf_filename, create_pdf, merge_pdfs_by_reimburse_to, resolve_reimburse_to
from app.schemas.reimbursement import AttachmentData, ReimbursementRecordData
from app.services.record_domain import add_version, build_content_hash
from app.services.status_update import update_reimbursement_status
from app.services.warning_export import invoice_numbers_from_pdf, unique_preserve

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class GeneratedFile:
    file_name: str
    local_path: Path
    file_type: str
    download_url: str


@dataclass(frozen=True)
class ProcessingResult:
    title: str
    message: str
    files: list[GeneratedFile]
    processed_count: int
    skipped_count: int = 0
    notes: list[str] = field(default_factory=list)


def _timestamp() -> str:
    return datetime.now().strftime("%Y-%m-%d_%H-%M-%S")


def _download_url_for(path: Path) -> str:
    init_config()
    settings = load_settings(mode_override="download")
    resolved = path.resolve()
    buckets = {
        "downloads": settings.download_dir,
        "output_pdfs": settings.output_dir,
        "fapiao": settings.fapiao_dir,
    }
    for bucket, directory in buckets.items():
        try:
            relative = resolved.relative_to(Path(directory).resolve())
        except ValueError:
            continue
        return f"/downloads/{bucket}/{relative.as_posix()}"
    return ""


def _db_attachments_for_record(session: Session, notion_page_id: str) -> list[dict]:
    attachments = session.scalars(
        select(ReimbursementAttachment).where(
            ReimbursementAttachment.notion_page_id == notion_page_id,
            ReimbursementAttachment.notion_file_url.is_not(None),
        )
    ).all()
    return [
        {
            "url": item.notion_file_url,
            "id": item.file_name or item.id,
            "name": item.file_name or str(item.id),
        }
        for item in attachments
        if item.notion_file_url
    ]


def _attachments_for_record(
    session: Session,
    notion_page_id: str,
    settings=None,
    notion=None,
) -> list[dict]:
    if settings is not None and notion is not None:
        try:
            page = notion.pages.retrieve(page_id=notion_page_id)
            files = extract_property_value(page, settings.files_property_name) or []
            if files:
                return files
        except Exception as exc:
            logger.warning(
                "Could not refresh Notion attachments for %s, using local cache: %s",
                notion_page_id,
                exc,
            )

    return _db_attachments_for_record(session, notion_page_id)


def invoice_numbers_from_paths(pdf_paths: list[Path]) -> list[str]:
    numbers: list[str] = []
    for path in pdf_paths:
        numbers.extend(invoice_numbers_from_pdf(path))
    return unique_preserve(numbers)


def format_invoice_number_value(numbers: list[str]) -> str:
    return " / ".join(unique_preserve(numbers))


def _local_number_hash_payload(record: ReimbursementRecord, attachments: list[ReimbursementAttachment], number: str):
    return {
        "number": number,
        "title": record.title,
        "status": record.status,
        "amount": record.amount,
        "applicant": record.applicant,
        "reimbursed_to": record.reimbursed_to,
        "remark": record.remark,
        "attachments": [
            {
                "file_name": item.file_name,
                "file_type": item.file_type,
            }
            for item in attachments
        ],
    }


def write_invoice_numbers(
    notion_page_id: str,
    pdf_paths: list[Path],
    *,
    session: Session | None = None,
    settings=None,
    notion=None,
    number_property_type: str = "rich_text",
) -> str | None:
    """Write extracted invoice numbers to Notion 编号 and the local record."""
    numbers = invoice_numbers_from_paths(pdf_paths)
    if not numbers:
        return None
    value = format_invoice_number_value(numbers)
    token = getattr(settings, "notion_token", None) if settings is not None else None
    if notion is not None and isinstance(token, str) and token:
        update_page_text_property(
            notion,
            notion_page_id,
            settings.number_property_name,
            value,
            property_type=number_property_type or "rich_text",
        )
    if session is None:
        return value

    record = session.scalar(
        select(ReimbursementRecord).where(
            ReimbursementRecord.notion_page_id == notion_page_id
        )
    )
    if record is None or record.number == value:
        return value

    now = datetime.utcnow()
    attachments = session.scalars(
        select(ReimbursementAttachment).where(
            ReimbursementAttachment.notion_page_id == notion_page_id
        )
    ).all()
    record.number = value
    record.last_synced_at = now
    record.content_hash = build_content_hash(_local_number_hash_payload(record, attachments, value))
    add_version(
        session,
        ReimbursementRecordData(
            notion_page_id=record.notion_page_id,
            notion_url=record.notion_url,
            number=record.number,
            title=record.title,
            status=record.status,
            amount=record.amount,
            applicant=record.applicant,
            reimbursed_to=record.reimbursed_to,
            remark=record.remark,
            attachments=[
                AttachmentData(
                    file_name=item.file_name,
                    file_type=item.file_type,
                    notion_file_url=item.notion_file_url,
                )
                for item in attachments
            ],
            content_hash=record.content_hash,
            notion_created_time=record.notion_created_time,
            notion_last_edited_time=record.notion_last_edited_time,
            raw_properties_json=record.raw_properties_json,
        ),
        sync_run_id=None,
        today=now.date(),
    )
    session.commit()
    return value


def _number_property_type(notion, settings) -> str:
    try:
        return (
            get_database_property_type(
                notion,
                settings.notion_page_id,
                settings.number_property_name,
            )
            or "rich_text"
        )
    except Exception as exc:
        logger.warning("Could not read 编号 property type: %s", exc)
        return "rich_text"


def _download_record_pdfs(session, record, settings, notion) -> list[Path] | None:
    """Save a record's PDF attachments into the fapiao directory.

    Returns None when the record has no downloadable PDF.
    """
    media_items = _attachments_for_record(session, record.notion_page_id, settings, notion)
    if not media_items:
        return None
    downloaded_items = download_media(media_items, settings.download_dir)
    pdf_items = [item for item in downloaded_items if item.get("type") == "pdf"]
    if not pdf_items:
        return None

    saved_paths: list[Path] = []
    for item in pdf_items:
        source = Path(item["path"])
        target = resolve_download_path(
            settings.fapiao_dir,
            record.notion_page_id,
            source.name,
        )
        source.replace(target)
        saved_paths.append(target)
    return saved_paths


def read_invoice_numbers_from_records(
    session: Session,
    records: list[ReimbursementRecord],
    *,
    on_progress=None,
) -> ProcessingResult:
    """Read invoice numbers from uploaded PDFs and write them to 编号."""
    from app.invoice_parser import is_excluded_invoice_filename

    init_config()
    settings = load_settings(mode_override="download")
    notion = create_client(settings.notion_token)
    number_property_type = _number_property_type(notion, settings)
    numbered = 0
    skipped = 0

    for index, record in enumerate(records, start=1):
        try:
            saved_paths = _download_record_pdfs(session, record, settings, notion)
            if not saved_paths:
                skipped += 1
                continue
            invoice_paths = [
                path for path in saved_paths if not is_excluded_invoice_filename(path.name)
            ]
            value = None
            if invoice_paths:
                value = write_invoice_numbers(
                    record.notion_page_id,
                    invoice_paths,
                    session=session,
                    settings=settings,
                    notion=notion,
                    number_property_type=number_property_type,
                )
            if value:
                numbered += 1
            else:
                skipped += 1
        except Exception as exc:
            logger.warning(
                "Could not read invoice numbers for %s: %s",
                record.notion_page_id,
                exc,
            )
            skipped += 1
        finally:
            if on_progress:
                on_progress(processed=index, skipped=skipped, total=len(records))

    if numbered:
        message = f"已从发票读取发票号，写入 {numbered} 条编号。"
    else:
        message = "没有从发票中读到可写入编号的发票号。"
    if skipped:
        message += f" 跳过 {skipped} 条。"
    return ProcessingResult(
        title="读取发票号",
        message=message,
        files=[],
        processed_count=numbered,
        skipped_count=skipped,
    )


def generate_record_pdf(session: Session, notion_page_id: str) -> ProcessingResult:
    init_config()
    settings = load_settings(mode_override="download")
    notion = create_client(settings.notion_token)
    record = session.scalar(
        select(ReimbursementRecord).where(
            ReimbursementRecord.notion_page_id == notion_page_id
        )
    )
    if record is None:
        raise ValueError(f"Record not found: {notion_page_id}")

    media_items = _attachments_for_record(session, notion_page_id, settings, notion)
    if not media_items:
        return ProcessingResult(
            title="生成 PDF",
            message="该记录没有可下载附件。",
            files=[],
            processed_count=0,
            skipped_count=1,
        )

    downloaded_items = download_media(media_items, settings.download_dir)
    if not downloaded_items:
        return ProcessingResult(
            title="生成 PDF",
            message="附件下载失败或没有可识别的 PDF/图片。",
            files=[],
            processed_count=0,
            skipped_count=1,
        )

    output_path = settings.output_dir / build_pdf_filename(
        record.number or "NoNum",
        resolve_reimburse_to(record.reimbursed_to),
        record.title or "NoName",
    )
    person = resolve_reimburse_to(record.reimbursed_to)
    label_text = f"{person}_{record.number or 'NoNum'}_{record.title or 'NoName'}"
    create_pdf(downloaded_items, output_path, label_text=label_text)

    return ProcessingResult(
        title="生成 PDF",
        message="单条 PDF 已生成。",
        files=[
            GeneratedFile(
                file_name=output_path.name,
                local_path=output_path,
                file_type="pdf",
                download_url=_download_url_for(output_path),
            )
        ],
        processed_count=1,
    )


def generate_records_merged_pdf(
    session: Session,
    records: list[ReimbursementRecord],
    update_status: bool = False,
    on_progress=None,
    requested_by: str = "web-bulk-pdf",
) -> ProcessingResult:
    init_config()
    settings = load_settings(mode_override="download")
    generated_paths: list[Path] = []
    generated_records: list[ReimbursementRecord] = []
    skipped = 0

    for index, record in enumerate(records, start=1):
        try:
            result = generate_record_pdf(session, record.notion_page_id)
            if result.files:
                generated_paths.append(result.files[0].local_path)
                generated_records.append(record)
            else:
                skipped += 1
        except Exception as exc:
            logger.warning("Could not generate PDF for %s: %s", record.notion_page_id, exc)
            skipped += 1
        if on_progress is not None:
            on_progress(
                processed=len(generated_records) + skipped,
                skipped=skipped,
                phase="pdf",
                total=len(records),
                index=index,
            )

    if not generated_paths:
        return ProcessingResult(
            title="批量生成 PDF",
            message="没有生成任何 PDF。",
            files=[],
            processed_count=0,
            skipped_count=skipped,
        )

    merged_paths = merge_pdfs_by_reimburse_to(
        generated_paths,
        settings.output_dir,
        prefix=f"merged_selection_{_timestamp()}",
    )

    updated_count = 0
    if update_status:
        pdf_settings = load_settings(mode_override="pdf")
        for record in generated_records:
            try:
                update_reimbursement_status(
                    notion_page_id=record.notion_page_id,
                    expected_old_status=record.status,
                    new_status=pdf_settings.status_processed,
                    requested_by=requested_by,
                    settings=pdf_settings,
                )
                updated_count += 1
            except Exception as exc:
                logger.warning(
                    "Could not update status for %s after PDF generation: %s",
                    record.notion_page_id,
                    exc,
                )
                skipped += 1
            if on_progress is not None:
                on_progress(
                    processed=len(generated_records) + skipped,
                    skipped=skipped,
                    phase="status",
                    total=len(records),
                    index=len(generated_records),
                )

    message = f"已按报销人合并生成 {len(merged_paths)} 个 PDF。"
    if update_status:
        message += f" 已更新 {updated_count} 条 Notion 状态。"

    return ProcessingResult(
        title="批量生成 PDF",
        message=message,
        files=[
            GeneratedFile(
                file_name=merged_path.name,
                local_path=merged_path,
                file_type="pdf",
                download_url=_download_url_for(merged_path),
            )
            for merged_path in merged_paths
        ],
        processed_count=len(generated_paths),
        skipped_count=skipped,
    )


def generate_fapiao_delivery_from_records(
    session: Session,
    records: list[ReimbursementRecord],
    *,
    on_progress=None,
) -> ProcessingResult:
    from app.invoice_parser import is_excluded_invoice_filename
    from app.invoice_to_delivery import default_delivery_excel_path, generate_delivery_excel

    init_config()
    settings = load_settings(mode_override="download")
    notion = create_client(settings.notion_token)
    skipped = 0
    numbered = 0
    processed_records = 0
    batch_paths: list[Path] = []
    amount_checks: list[tuple[str, float | None, list[Path]]] = []
    number_property_type = _number_property_type(notion, settings)

    for index, record in enumerate(records, start=1):
        try:
            saved_paths = _download_record_pdfs(session, record, settings, notion)
            if not saved_paths:
                skipped += 1
                continue

            invoice_paths = [
                path for path in saved_paths if not is_excluded_invoice_filename(path.name)
            ]
            try:
                if invoice_paths and write_invoice_numbers(
                    record.notion_page_id,
                    invoice_paths,
                    session=session,
                    settings=settings,
                    notion=notion,
                    number_property_type=number_property_type,
                ):
                    numbered += 1
            except Exception as exc:
                logger.warning(
                    "Could not write invoice numbers for %s: %s",
                    record.notion_page_id,
                    exc,
                )

            processed_records += 1
            batch_paths.extend(saved_paths)
            amount_checks.append(
                (record.title or record.notion_page_id, record.amount, list(invoice_paths))
            )
        except Exception as exc:
            logger.warning(
                "Could not prepare intake files for %s: %s",
                record.notion_page_id,
                exc,
            )
            skipped += 1
        finally:
            if on_progress:
                on_progress(processed=index, skipped=skipped, total=len(records))

    if not batch_paths:
        return ProcessingResult(
            title="生成入库信息",
            message="没有找到可用于生成入库信息的 PDF 发票。",
            files=[],
            processed_count=0,
            skipped_count=skipped,
        )

    seen_keys: set[str] = set()
    unique_paths: list[Path] = []
    for path in batch_paths:
        key = str(path.resolve())
        if key in seen_keys:
            continue
        seen_keys.add(key)
        unique_paths.append(path)

    output_path = default_delivery_excel_path(settings.fapiao_dir)
    excel = generate_delivery_excel(
        settings.fapiao_dir,
        output_path,
        pdf_paths=unique_paths,
        amount_checks=amount_checks,
    )
    message = (
        f"入库信息 Excel 已生成，写入 {excel.item_count} 行（{excel.invoice_count} 张发票）。"
    )
    if numbered:
        message += f" 已将 {numbered} 条发票号写入编号。"
    if excel.skipped:
        message += f" {len(excel.skipped)} 个文件未写入明细。"
    if excel.warnings:
        message += f" {len(excel.warnings)} 条核对提示，已标红并写入「未写入或异常」表。"
    notes = [f"{issue.file_name}：{issue.reason}" for issue in excel.skipped]
    notes.extend(excel.warnings)
    return ProcessingResult(
        title="生成入库信息",
        message=message,
        files=[
            GeneratedFile(
                file_name=output_path.name,
                local_path=output_path,
                file_type="xlsx",
                download_url=_download_url_for(output_path),
            )
        ],
        processed_count=processed_records,
        skipped_count=skipped,
        notes=notes,
    )


def download_attachments_from_records(
    session: Session,
    records: list[ReimbursementRecord],
) -> ProcessingResult:
    init_config()
    settings = load_settings(mode_override="download")
    notion = create_client(settings.notion_token)
    downloaded_files: list[GeneratedFile] = []
    skipped = 0

    for record in records:
        media_items = _attachments_for_record(session, record.notion_page_id, settings, notion)
        if not media_items:
            skipped += 1
            continue

        downloaded_items = download_media(media_items, settings.download_dir)
        if not downloaded_items:
            skipped += 1
            continue

        for item in downloaded_items:
            path = Path(item["path"])
            downloaded_files.append(
                GeneratedFile(
                    file_name=path.name,
                    local_path=path,
                    file_type=item.get("type", "file"),
                    download_url=_download_url_for(path),
                )
            )

    return ProcessingResult(
        title="只下载附件",
        message="附件下载完成，不生成 PDF，也不更新 Notion 状态。",
        files=downloaded_files,
        processed_count=len(downloaded_files),
        skipped_count=skipped,
    )


def cleanup_generated_artifacts() -> ProcessingResult:
    init_config()
    settings = load_settings(mode_override="download")
    existing_dirs = [
        path
        for path in (settings.download_dir, settings.output_dir)
        if Path(path).exists()
    ]
    cleanup_artifacts(settings.download_dir, settings.output_dir)
    return ProcessingResult(
        title="清理临时文件",
        message="downloads 和 output_pdfs 已清理。",
        files=[],
        processed_count=len(existing_dirs),
        skipped_count=0,
    )


def clear_runtime_data() -> ProcessingResult:
    init_config()
    settings = load_settings(mode_override="download")
    subdirs = sorted(p for p in settings.data_dir.iterdir() if p.is_dir())
    item_count = sum(1 for subdir in subdirs for _ in subdir.iterdir())
    return_code = clear_all_data(["--yes"])
    return ProcessingResult(
        title="清空 data",
        message="data 目录下的子目录内容已清空。" if return_code == 0 else "清空 data 时发生错误。",
        files=[],
        processed_count=item_count if return_code == 0 else 0,
        skipped_count=0 if return_code == 0 else item_count,
    )
